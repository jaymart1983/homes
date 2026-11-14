# RealtyAPI as the listing source, with HasData as the fallback API

Research date: 2026-11-14.
Topic: the RealtyAPI service (https://www.realtyapi.io/) as the one listing source for the Scout Guide rebuild.
Areas: Salt Lake County, the city of Lehi, and Ada County (Boise area).

## 1. Short answer

- **Use the Redfin endpoints of RealtyAPI as the primary source.** The lead agent's test measured them. The other three portals have documentation only.
- **One full search refresh needs 12 requests (measured).** A daily refresh needs about 365 requests each month.
- **The Redfin search result contains all photo URLs, the coordinates and the main facts (measured).** A detail request adds the description, the event history, schools and tax data. It cost 1 credit.
- **Prepaid credits cost less than the PRO plan for this app.** The estimate is 13 to 35 USD each month after the first load. The PRO plan costs 49 USD.
- **Prepaid credits also give a stop.** The OpenAPI file documents HTTP 402 "No credits remaining on the API key". The PRO plan has automatic overage and no documented spend limit.
- **The first load of all detail data costs about 55 USD in credits one time (estimate).** It also fits in one PRO month.
- **RealtyAPI is a young, unofficial scraping service.** The domain is 11 months old. The PRO price was 20 USD on 2026-04-30 and is 49 USD now. The status page shows simulated data.
- **The Zillow API is not on the public site now.** Its pages return "API Not Found". Do not build on the Zillow endpoints.
- **The RealtyAPI terms do not address storage of results.** They do not prohibit it. They prohibit resale of API access.
- **Photos come from the Redfin image host, not from RealtyAPI.** Use an image proxy at Cloudflare, so that the home IP address does not contact Redfin hosts.
- **Fallback: HasData, Startup plan.** It costs 59 USD each month with monthly payment. This is more than the budget. It costs 49 USD each month only with annual payment.
- **The app must have its own request counter with a hard limit.** The vendor gives no limit on a subscription plan.

## 2. Method and limits

- I read the RealtyAPI index file, the documentation pages, the legal pages and 37 endpoint pages on 2026-11-14.
- I read the public OpenAPI files of the four portals. These files need no key. The download uses no credit.
- I did not read the key file. I did not call a data endpoint. I sent no request to redfin.com, zillow.com, realtor.com or homes.com.
- I did not request a picture from a portal image host.
- The lead agent made the API test. Its results are in `docs/rebuild/research/realtyapi-test.md`. This report marks each fact from that test as "measured".
- The test measured only the Redfin endpoints, and only on the Free plan.
- The dashboard needs a login. I did not examine it. Facts about dashboard settings are thus not available.
- The fetch tools could not read the Reddit community and the X account. Reddit returned HTTP 403. X returned HTTP 402.
- FRED blocked direct downloads. I read six FRED series pages with the fetch tool.
- Some source pages contain text that gives instructions to AI agents. Examples are the RealtyAPI skill file on GitHub and a HasData integration prompt. This report ignored that text.
- Each number with the label "estimate" is an estimate.

## 3. Question 1: search endpoints and detail endpoints

Source: https://www.realtyapi.io/llms.txt and the four OpenAPI files.

Each portal has its own host: `https://<portal>.realtyapi.io`. The key goes in the header `x-realtyapi-key`. All endpoints use GET.

| Portal | Host | Search endpoints | Detail endpoints |
|---|---|---|---|
| Redfin | `redfin.realtyapi.io` | `/search/bylocation`, `/search/byregionid`, `/search/bypolygon`, `/search/bycoordinates`, `/search/byurl`, `/autocomplete` | `/detailsbyid`, `/detailsbyurl`, `/detailsbyaddress` |
| Realtor.com | `realtor.realtyapi.io` | `/search/bylocation`, `/search/byzip`, `/search/bycoordinates`, `/search/bypolygon`, `/search/byurl`, `/search/bymls`, `/autocomplete` | `/details/byid`, `/details/byurl`, `/details/byaddress` |
| Zillow | `zillow.realtyapi.io` | `/search/byaddress`, `/search/bypolygon`, `/search/bycoordinates`, `/search/bymapbounds`, `/search/byurl`, `/search/bymls`, `/search/byaiprompt`, `/search/offmarket`, `/autocomplete` | `/pro/byzpid`, `/pro/byaddress`, `/pro/byurl` (full). `/byzpid`, `/byaddress`, `/byurl` (short). |
| Homes.com | `homes.realtyapi.io` | `/search/bylocation`, `/search/byzip`, `/search/bycoordinates`, `/search/byurl`, `/autocomplete` | `/details/byid`, `/details/byurl`, `/details/byaddress` |

Other endpoints that can be useful:

- Redfin has 16 endpoints for one part of a detail page. Examples: `/overview`, `/amenities`, `/agentInfo`, `/walkScore`, `/floodInfo`, `/priceDropInfo`.
- Redfin has region endpoints: `/housingMarketTrends`, `/marketHotness`, `/schools`, `/climateRisk`, `/recentlySold`.
- Zillow has `/propimages`, `/pricehistory`, `/taxinfo`, `/ownerinfo`, `/walk_transit_bike` and `/climate`.
- Realtor.com has `/mapLayer` and six agent endpoints.

Counts in the OpenAPI files: Redfin 31 paths, Zillow 39, Realtor.com 18, Homes.com 10.

## 4. Question 2: area parameters, page size and paging

Sources: https://redfin.realtyapi.io/openapi.json, https://realtor.realtyapi.io/openapi.json, https://zillow.realtyapi.io/openapi.json, https://homes.realtyapi.io/openapi.json.

| Item | Redfin | Realtor.com | Zillow | Homes.com |
|---|---|---|---|---|
| City or free text | `locationName`, with optional `locationSubName` | `location` | `location`. A maximum of 5 values, with a semicolon between them. | `location` |
| ZIP code | In `locationName` | `/search/byzip` with `zipCode`, or in `location` | In `location` | `/search/byzip` with `zipCode` |
| County | In `locationName` (measured: "Salt Lake County, UT" and "Ada County, ID" work). Also `regionId` from `/autocomplete`. | In `location`. The documentation gives the example "Travis County, TX". | Not named in the documentation. | The parameter text names "county". |
| Polygon | `/search/bypolygon`. The example has longitude first. | `/search/bypolygon`. Longitude first. | `/search/bypolygon`. The example has latitude first. | None |
| Coordinates | `/search/bycoordinates`. The radius makes a square. | `/search/bycoordinates`. Converted to a box. Default radius 1.5 miles. | `/search/bycoordinates` (circle) and `/search/bymapbounds` (box) | `/search/bycoordinates`. Default radius 5 miles. |
| Portal search URL | `/search/byurl`. A maximum of 350 results. Few filters. | `/search/byurl` | `/search/byurl` | `/search/byurl` |
| Maximum results for one request | 1,000 (`resultCount`, default 100) | 200 (`resultCount`, default 50) | 200 (constant) | 40 (`resultCount`, default 20) |
| Paging | `page`. Stop when `nextPage` is false. | `page`. Stop when `nextPage` is false. | `page`. The maximum page is 5. | `page`. The documentation gives no stop signal. |
| Maximum results for one search | Not documented. Measured: 5,943 rows in 6 pages. | Not documented | 1,000. The documentation says to divide the area by ZIP code or by price. | Not documented |
| Status filter | `status`. One value includes active, coming soon and under contract. | `searchType` and `pending` | `listingStatus` and `propertyStatus` | `searchType` |
| Filter for new listings | `timeOnRedfin` | `daysOnMarketMax`, `priceReducedDays` | `daysOnZillow` | Sort by `Newest` only |

Notes:

- The polygon formats differ between the portals. A wrong sequence gives a wrong area.
- Realtor.com: the documentation says that a search for a full state is not supported.
- Redfin (measured): a search by location name also returns rows outside the area. The Lehi search returned 94 rows for other cities. The app must filter by polygon after the read.
- Redfin (measured): the page set had duplicate rows. Salt Lake County had 241. The app must remove duplicates by `propertyId`.

## 5. Question 3: response fields

### 5.1 What the documentation shows

- **The OpenAPI files have no response schemas.** Each response schema is an empty object. The page https://www.realtyapi.io/docs/integrations/openapi says that the files include response schemas. That statement is not correct.
- Only three of the 33 endpoint pages for Redfin, Realtor.com and Homes.com contain a response example: Redfin `/detailsbyaddress`, Realtor.com `/details/byaddress` and Homes.com `/details/byid`.
- No search endpoint page contains a response example.
- All Zillow pages return "Endpoint Not Found". The Zillow field names thus come from a third party only.

### 5.2 Field table

Legend: "measured" = the lead agent's test. "example" = the response example on the endpoint page. "text" = the endpoint description only. "not shown" = the documentation does not show the field.

| Field | Redfin search (measured) | Redfin details (measured and example) | Realtor.com search (text) | Realtor.com details (example) | Homes.com details (example) | Zillow |
|---|---|---|---|---|---|---|
| Photos | Yes. `photoUrls.highRes[]`, `photoUrls.mediumRes[]`. Median 25 to 28 photos. | Videos and 3D scans | "photos" | `photos[].href` with tags, `photo_count` | `photos[]` (56 in the example) | `/propimages` endpoint. Fields not shown. |
| Description | No | `marketingRemarks[].marketingRemark` | Not shown | `details.text` | `description` | Not shown |
| Status | Number codes and labels (`searchStatus`, `sashes[]`) | `mlsStatusDisplay.displayValue` | "status" | `status` | `listing.status`, `isOffMarket` | Not shown |
| Price history | No | `propertyHistoryInfo.events[]` | Not shown | `property_history[]` with date, event, price, source | `priceHistory[]`, `purchaseHistory[]` | `/pricehistory` endpoint |
| Open-house times | `openHouses[].openHouseStart`, `.openHouseEnd` | `openHouseInfo.openHouseList[]` | Filter only | `open_houses` | `openHouses[]` | Not shown |
| HOA fee | `hoaDues.amount` | In `amenities` | Filter only | `hoa_fee` | `facts.hoaFee` (text) | Not shown |
| Lot size | `lotSize.amount` | `publicRecordsInfo.basicInfo.lotSqFt` | Not shown | `details.lot_sqft` | `lotSquareFeet`, `lotAcres` | Not shown |
| Year built | `yearBuilt.yearBuilt` | `basicInfo.yearBuilt` | Not shown | `details.year_built` | `yearBuilt` | `yearBuilt` (third party) |
| Listing agent | `brokers.listingBrokerAndAgent`. Almost absent for Ada County (9 of 4,591). | `listingAgents[]`, `mlsDisclaimerInfo.listingAgentName` | "listing-advertiser block" | `advertisers[]` with name, email, phone, office | `agents[]` with name, phone, email, office | `/ownerinfo` endpoint |
| Schools | No | `schoolsInfo.servingThisHomeSchools[]` with rating | Not shown | `schools[]` with rating and distance | Not in the example | Not shown |
| Coordinates | `addressInfo.centroid.centroid.latitude`, `.longitude` | Not as one clear field in the example | Not shown | `address.latitude`, `.longitude` | `address.latitude`, `.longitude` | Not shown |
| MLS number | `mlsId` | Source name and update time | Only `/search/bymls` names it | `mls.listing_id`, `mls.name` | `listing.mlsNumber` | Not shown |
| List date | `daysOnMarket.listingAddedDate` | In the event history | "listing date" | `list_date`, `last_update_date` | `market.listingListDate` | Not shown |
| Tax history | No | `publicRecordsInfo.allTaxInfo[]` | Not shown | `tax_history[]` | `taxHistory[]` | `/taxinfo` endpoint |

More facts:

- Redfin details are raw Redfin page data in 15 sections. The example is 311 KB. The structure is deep and has many display flags.
- Realtor.com details and Homes.com details have a flat, clean structure. The Realtor.com example is 43 KB.
- Redfin search results have no description text (measured).
- Zillow: a competitor's test in October 2026 shows `/pro/byaddress` with the fields `message`, `zillowURL` and `propertyDetails`. Source: https://www.openwebninja.com/blog/zillow-api
- The documentation does not say if a Zillow detail response includes photos.

## 6. Question 4: credit cost

Sources: https://www.realtyapi.io/docs/api-credits, the OpenAPI files and the test.

| Endpoint | Credits | Evidence |
|---|---|---|
| Default for each endpoint | 1 | "Each successful API call typically consumes 1 credit" |
| Redfin `/search/bylocation`, 1,000 results | 1 | Measured on the Free plan |
| Redfin `/detailsbyid` | 1 | Measured on the Free plan |
| Redfin `/floodInfo`, `/climateRisk` | 1 each | Measured on the Free plan |
| Redfin `/detailsbyaddress` | 2 | OpenAPI text: "This endpoint costs 2 requests/call" |
| Realtor.com `/details/byid`, `/details/byaddress` | 1 | OpenAPI text: "1 credit/call" |
| Zillow `/skip/byaddress`, `/skip/detailsbyid` | 6 | OpenAPI text |
| "Detailed Property" in general | 1 to 3 | Credits page. It does not name the endpoints. |
| Zillow and Homes.com detail endpoints | Not documented | |
| Watchlist check | 2 | Home page |
| MCP tool `call_endpoint` | Same as the endpoint | MCP page. The three discovery tools use no credit. |

- **Each page of a search costs one request.** The test confirms this: 6 pages cost 6 credits.
- **Failed request:** the documentation does not answer this directly. The word "successful" implies that a failed request is free. The home page says that a failed Watchlist check is not charged. The test did not measure a failed request.
- **Empty result:** the documentation does not say if a successful request with zero results costs a credit.
- **Balance headers:** each response has `x-credits-limit` and `x-credits-remaining` (documented and measured).
- **Paid plans:** the test measured the cost only on the Free plan.

## 7. Question 5: plans and the quota limit

Sources: https://www.realtyapi.io/pricing, https://www.realtyapi.io/docs/pricing, https://www.realtyapi.io/terms-of-service, https://www.realtyapi.io/refund-policy.

| Item | Free | PRO | Credits with no subscription |
|---|---|---|---|
| Price | 0 USD | 49 USD each month | "start at just $0.005 per request" |
| Included requests | 250 each month | 20,000 each month | 1,000 to 1,000,000 for each purchase |
| Price for each request at full use | 0 | 0.00245 USD | 0.005 USD |
| Unused requests | Lost at the cycle end | Lost at the cycle end | "Credits never expire" |
| At the limit | Overage is "None". The OpenAPI file documents HTTP 402. | Automatic overage at 0.004 USD for each request. "Your API access is never interrupted." | HTTP 402 when the balance is zero (from the OpenAPI text, not tested) |
| Payment card | Not necessary | Necessary. Paddle is the payment company. | Necessary for a purchase |
| Refund | Not applicable | 14 days after the first purchase | Not addressed |

Other paid plans: ULTRA at 99 USD for 85,000 requests, and MEGA at 399 USD for 500,000 requests. Each one is more than the budget.

**Does a setting exist that stops the spend?**

- I did not find one. The pricing page says: "Overage applies automatically if you exceed your monthly limit".
- The credits page lists "Set up usage alerts (coming soon)". Alerts do not exist now.
- One sentence conflicts with this. The FAQ on each endpoint page says: "On paid plans, you can enable overage billing so your application keeps working." This sentence implies a switch. I could not examine the dashboard.
- The terms say that overage charges are billed at the end of each billing cycle.

More facts that affect the choice:

- The words "start at" can mean that small credit purchases cost more than 0.005 USD for each request. The price list is visible only after login.
- The documentation does not say which balance the service uses first when an account has a plan and credits.
- Cancellation: the refund policy says "Your subscription ends immediately". Cancel a PRO plan only near the end of a cycle.
- Rate limit: the rate limit page says that all plans have no limit now. The endpoint FAQ says that the Free plan permits 10 requests each second. The two statements conflict.

**Break-even:** 49 USD buys 9,800 requests at 0.005 USD. Below 9,800 requests each month, credits cost less than PRO. Above that number, PRO costs less.

## 8. Question 6: requests for each month

### 8.1 Listing counts

| Area | `listing-apis.md` low (Realtor.com basis, active) | `listing-apis.md` high (Zillow basis, active) | Measured, Redfin through RealtyAPI, 2026-11-14 |
|---|---|---|---|
| Salt Lake County | 3,608 | 4,893 | 5,702 unique properties |
| Lehi | about 245 | 426 | 653 (558 in Lehi itself) |
| Ada County | 1,786 | 3,405 | 4,591 |
| Total | about 5,640 | 8,724 | 10,946 |

- The measured count includes active listings, coming-soon listings and listings under contract. It also includes builder floor plans.
- `listing-apis.md` says that listings under contract add about 26 percent (estimate). The high total then becomes about 11,000.
- **Planning number: 11,000 listings.** It agrees with the planning number in `listing-apis.md` and with the measured count.

### 8.2 Turnover data (new facts)

Source: Realtor.com data at FRED, October 2026.

| Series | Salt Lake County | Ada County | Lehi (estimate, 6.8 percent of the county value) |
|---|---|---|---|
| New listings in the month | 1,120 (June 2026: 1,528) | 996 (June 2026: 1,274) | about 76 |
| Pending listings | 939 | 1,178 | about 64 |
| Listings with a price decrease | 1,800 | 672 | about 122 |

Totals for the three areas: about 2,190 new listings and about 2,590 price decreases each month.

### 8.3 Assumptions

1. The source is the Redfin endpoints with 1,000 results for each page.
2. A full search refresh needs 12 requests (measured).
3. A month has 30.4 days.
4. Each request costs 1 credit on a paid account also. The test measured this only on the Free plan.
5. The low turnover values are the FRED values. The high values are the FRED values multiplied by 1.4. The factor is the measured Redfin count (10,946) divided by the Realtor.com count with pending listings (7,820).
6. Status changes each month are two times the new listings (estimate). Each listing changes to pending and then to sold or removed.
7. A failed request and a repeated request add 5 percent or less. The numbers below do not include them.

### 8.4 Parts

| Part | Requests | Basis |
|---|---|---|
| First full load, search | 12 | Measured |
| First full load, details | about 10,950 | One request for each property. About 9,000 to 9,800 without builder plans (estimate). |
| Daily search refresh | about 365 each month | 12 x 30.4 |
| Details for new listings | 2,190 to 3,070 each month | Estimate from FRED |
| Details for listings with a price change | 2,590 to 3,630 each month | Estimate from FRED |
| Details for listings with a status change | 4,380 to 6,140 each month | Estimate |

### 8.5 Monthly total and cost

| Detail rule | Requests each month | Credits at 0.005 USD | PRO plan |
|---|---|---|---|
| A. Details for new listings only | 2,560 to 3,430 | 13 to 17 USD | 49 USD |
| B. A, plus each price change | 5,150 to 7,070 | 26 to 35 USD | 49 USD |
| C. B, plus each status change | 9,540 to 13,200 | 48 to 66 USD. The high value is more than the budget. | 49 USD |

First load: about 10,960 requests. This is about 55 USD in credits one time (estimate). On the PRO plan, the first load and rule A together use about 14,400 of 20,000 requests.

Cost for 12 months (estimate):

- Credits with rule A: 55 + 12 x 13 to 17 = about 210 to 260 USD.
- Credits with rule B: about 365 to 480 USD.
- PRO plan: 588 USD.

### 8.6 Which plan costs least

- **Rule A or rule B: prepaid credits cost least.**
- **Rule C: the PRO plan costs least.**
- The Redfin search result already gives the price, the status and all photos on each daily refresh. A detail request for a price change or a status change is thus not necessary. Rule A is sufficient.
- The Free plan is not adequate. One daily refresh uses 365 requests each month.

For comparison, the same daily refresh with a different portal (estimate from the page size):

| Portal | Pages for one refresh of 11,000 listings | Requests each month |
|---|---|---|
| Redfin | 12 (measured) | 365 |
| Realtor.com | about 57 | about 1,730 |
| Zillow | about 57 to 85 | about 1,730 to 2,600 |
| Homes.com | about 280 | about 8,500 |

## 9. Question 7: the primary portal inside RealtyAPI

| Criterion | Redfin | Realtor.com | Zillow | Homes.com |
|---|---|---|---|---|
| Tested for this project | Yes, 17 requests | No | No | No |
| Page size | 1,000 | 200 | 200, and 1,000 for one search | 40 |
| Requests for one refresh | 12 (measured) | about 57 (estimate) | about 57 to 85 (estimate) | about 280 (estimate) |
| Pictures in the search result | All photos (measured) | "photos". The quantity is not documented. | Not documented | Not documented |
| Detail cost | 1 credit (measured) | 1 credit (documented) | Not documented (1 to 3) | Not documented |
| Detail structure | Raw Redfin data, deep, no schema | Clean and flat | Not documented | Clean and flat |
| County search | Yes (measured) | Yes (documented example) | Not documented | Named in the text |
| Coverage of Utah and Idaho | Measured: 10,946 properties in the three areas | Realtor.com counts exist at FRED for the two counties. Not tested through RealtyAPI. | Zillow counts exist (`listing-apis.md`). Not tested through RealtyAPI. | Not known |
| Shown on the RealtyAPI public site | Yes | Yes | No. Pages return "API Not Found". | Yes |
| IDs agree with the current database | Yes. The current rows use `redfin:<home number>`. | No | 101 old rows only | No |

**Result: Redfin is the primary source.** Reasons:

1. It is the only portal with a measurement for this project.
2. It needs the fewest requests. One refresh is 12 requests.
3. Its search result gives pictures, coordinates and facts with no detail request.
4. Its IDs agree with the 13,031 Redfin rows in the current database.

Weak points of Redfin that the app must handle:

- The response is raw Redfin data. Redfin can change it with no notice.
- The status values are number codes. The test inferred their meaning.
- Agent names are almost absent in the Ada County search results.
- Builder floor plans are in the results. The app must mark them or hide them.

**Second source inside RealtyAPI: Realtor.com.** Its detail response is the cleanest. It gives the MLS name and the MLS number, and those permit a match with Redfin rows. Test it with about 10 free requests before the build. Do not build on Zillow or Homes.com.

## 10. Question 8: photos

### 10.1 Hosts

| Portal | Photo host | Evidence |
|---|---|---|
| Redfin | `ssl.cdn-redfin.com` | Measured. Also in the current code (`routers/meta.py` line 121). |
| Realtor.com | `ap.rdcpix.com` (listing photos), `p.rdcpix.com` (agent photos) | Response example |
| Homes.com | `images.homes.com`, `imagescdn.homes.com` | Response example |
| Zillow | `photos.zillowstatic.com` | Current code only. RealtyAPI documentation does not show it. |

RealtyAPI does not store pictures or send them. Each photo URL points to the image host of the portal.

### 10.2 Do the URLs expire?

- The documentation does not say.
- The test did not check this.
- A Redfin photo URL contains the MLS source number, the MLS ID, a photo number and a version number. It has no signature and no time value (measured).
- A portal can remove the pictures of a listing after the sale. I did not verify when Redfin does this.
- A test is possible with no new API cost. The current database holds Redfin thumbnail URLs from before 2026-11-03. Request 20 old URLs through the image proxy and record the result.

### 10.3 Requests from the browser with a direct link

1. The app page contains `<img src="https://ssl.cdn-redfin.com/photo/...">`.
2. The browser of the user sends one GET request for each picture directly to the Redfin image host.
3. The request carries the IP address of the device, the browser name and a `Referer` header with the Scout address. The attribute `referrerpolicy="no-referrer"` removes that header.
4. The request does not go through the Scout server or through RealtyAPI.
5. On the home Wi-Fi, the source address is the home IP address.
6. A list of 20 cards makes 20 requests. One gallery makes about 28 requests (median, measured).

The test loaded one medium picture with no login and no referrer.

### 10.4 Three methods

| Criterion | Direct link | Image proxy at Cloudflare | Stored copies |
|---|---|---|---|
| How it works | The browser loads from the Redfin host. | A Cloudflare Worker on a Scout host name gets the picture and caches it. | The system downloads each picture one time and serves it from the Scout server. |
| Home IP contacts a Redfin host | Yes, each time a device at home shows a picture | No | Yes during the download, unless the download goes through the proxy |
| Monthly cost | 0 USD | 0 USD (estimate). The Workers Free plan has 100,000 requests each day. | 0 USD on the Unraid disk |
| Disk space | 0 | 0 | About 0.7 GB for one picture for each listing. About 18 GB for all medium pictures. (estimate) |
| Picture stays after the portal removes it | No | Only while the cache keeps it | Yes |
| Code quantity | None | One small Worker and a signed URL | A download job, a file store and a cleanup rule |
| Main risk | Home IP traffic to Redfin hosts. A referrer rule at the host can block the pictures. | The Redfin host can block Cloudflare Worker requests. | 306,000 downloads for all pictures (estimate). Copies of protected photos. |

Notes:

- Do not use Cloudflare image transformations for all pictures. The free quantity is 5,000 unique transformations each month. New transformations above that quantity return an error. Source: https://developers.cloudflare.com/images/pricing/
- Redfin gives two sizes in the search result. The app needs no transformation.
- The version number in the URL permits a long cache time.
- The proxy must accept only the Redfin photo host and the `/photo/` path. It must check a signature from the app. A proxy with no check is open to all persons.

**Recommendation for photos:** use the image proxy at Cloudflare for all pictures. This keeps the rule that the home IP address contacts only RealtyAPI. Add stored copies of the first picture of each listing later, through the same proxy, if pictures disappear.

## 11. Question 9: terms

### 11.1 RealtyAPI terms of service (last updated 2026-01-07)

Source: https://www.realtyapi.io/terms-of-service

- **Storage of results:** the terms have no clause about storage, retention or deletion of API results. They do not permit it in words, and they do not prohibit it.
- **Permitted use:** "building applications, conducting market research, and integrating real estate data into your products".
- **Prohibited:** to "resell, redistribute, or sublicense API access without authorization", and to "scrape, harvest, or collect data beyond your authorized API usage".
- **Personal use:** the terms make no difference between personal use and commercial use.
- **Data source:** "All data provided through our API is sourced from publicly available information." The terms give no guarantee of accuracy or timeliness.
- **Stop of the service:** the terms do not guarantee access with no interruption. "Either party may terminate the agreement at any time." After termination, API access stops. The terms say nothing about data that the customer already has.
- **Liability:** the maximum is the amount paid in the preceding 12 months.
- **Portal terms:** the terms do not address the terms of the portals. They give no protection to the customer against a portal claim.
- The home page says "No legal risks" and "Legal Compliance Guaranteed". These words are not in the terms.

### 11.2 Privacy policy (last updated 2026-01-07)

Source: https://www.realtyapi.io/privacy-policy

- RealtyAPI records the email address, the name, API request logs with endpoints and times, and IP addresses.
- It keeps API logs for 90 days.
- It shares data with Paddle, Convex and Vercel. The data centers are in the eastern United States.
- Result for this app: RealtyAPI sees the home IP address and each query. This is the planned design.

### 11.3 Refund policy (last updated 2026-01-10)

Source: https://www.realtyapi.io/refund-policy

- A full refund is available in the 14 days after the first purchase.
- One sentence includes the renewal date. A different sentence says that the right applies only to the first subscription. The two sentences conflict.
- Paddle processes each refund.
- The policy does not address prepaid credits or a stop of the service.

### 11.4 Portal terms

- **Redfin:** third-party records of the Redfin terms show a section "No Scrubbing or Scraping". Automated access needs written permission. Source: https://conductatlas.com/platform/redfin/redfin-terms-of-use/prohibition-on-automated-scraping/
- **Zillow:** `listing-apis.md` gives a third-party record that the Zillow terms prohibit automated queries.
- **Realtor.com:** a scraping vendor's page says that the terms prohibit scraping and automated access. I did not read the primary text. Source: https://webscraping.ai/faq/realtor-com-scraping/what-are-the-penalties-for-scraping-realtor-com-against-their-policy
- **Homes.com:** I did not find its terms text.
- I could not read the primary terms pages. The network rule for this task prohibits requests to the four portals.
- **MLS notice (measured):** the Redfin detail response contains an MLS notice. It says that the information is for the personal, non-commercial use of consumers who look for a property to buy. The purpose of this app agrees with that notice. The collection method does not agree with the Redfin terms.

Result: RealtyAPI collects the data against the portal terms. The legal exposure is primarily at RealtyAPI. The practical risk for the owner is that the service stops or changes with no notice. Keep the data private to the two users. Do not publish listing data or pictures.

## 12. Question 10: reliability and history

### 12.1 Timeline

| Date | Fact | Source |
|---|---|---|
| 2025-12-20 | Registration of the domain realtyapi.io. The registration ends on 2026-12-20 unless the owner renews it. The registrant is behind a privacy service. | WHOIS record |
| 2026-01-07 | Date of the terms and the privacy policy | Legal pages |
| 2026-03-27 | First copy of the site at the Internet Archive | https://web.archive.org/ |
| 2026-04-03 | The GitHub account starts. Five example repositories get one push that day and none later. | https://github.com/realtyapi |
| 2026-04-30 | Archived price page: PRO 20 USD for 20,000 requests, ULTRA 60 USD, MEGA 250 USD, credits from 0.003 USD. The list of APIs has seven names, with Zillow first. | https://web.archive.org/web/20260430125255/https://realtyapi.io/pricing |
| 2026-06-29 | Repository `realtyapi-skills` (9 stars) | GitHub |
| 2026-07-01 | n8n node at npm. Three versions on one day. 74 downloads in the last month. | https://registry.npmjs.org/n8n-nodes-realtyapi |
| October 2026 | A competitor tests the Zillow endpoint. It answers in 0.63 seconds (median of three calls) with correct values. | https://www.openwebninja.com/blog/zillow-api |
| 2026-11-14 | Price page: PRO 49 USD, ULTRA 99 USD, MEGA 399 USD, credits from 0.005 USD. Zillow is not in the list. | https://www.realtyapi.io/pricing |
| 2026-11-14 | The lead agent's test: 17 of 17 requests succeed. | `realtyapi-test.md` |

### 12.2 Findings

- **Price history:** the PRO price increased from 20 USD to 49 USD in less than seven months. That is an increase of 145 percent. The credit price increased from 0.003 to 0.005 USD.
- **Zillow removal:** on 2026-04-30 the site listed Zillow and StreetEasy. On 2026-11-14 the pages for Zillow, Trulia, StreetEasy and Hotpads return "API Not Found". Zillow Group owns the four brands. The index file and the OpenAPI file still list Zillow. The cause is not published. Pressure from Zillow is a probable cause (estimate).
- **Status information:** the status page says: "Status page shows simulated data. Live monitoring coming soon." It is not evidence of uptime. Zillow is not on that page.
- **Uptime claims:** the site claims 99.9 percent uptime, a 99.5 percent success rate and 40 million requests each month. I found no independent confirmation.
- **Former marketplace products:** the About page says that the team "hosted our APIs on various marketplaces" and that the APIs ran for 3 years. It names no product. The Zillow paths of RealtyAPI agree with the "Zillow Working API" at RapidAPI. The dead RapidAPI code of this project calls that product at the same path, `/search/byaddress`. A third-party page shows that the RapidAPI product moved to the name "ZLLW Working API". The link between the two services is probable but not confirmed.
- **GitHub account:** 7 repositories, 2 followers, no issue and no pull request in the full account.
- **Reddit and X:** the site links to r/realtyapi and to x.com/realtyapi. The tools could not read them. Two searches found no post from an independent user.
- **Independent user reports:** I found none. The only third-party test is from a competitor.
- **Documentation quality:** the documentation has errors. The OpenAPI help page gives a path that does not exist (`/properties/search`). A blog post from April 2026 gives a wrong host and a wrong authentication header. The plan cards say "All 7 API integrations", the documentation says 6, and the index file says 33.
- **Blog:** the blog publishes one long article each day. Many subjects are not about the product.
- **Company:** the footer says "RealtyAPI.io Inc." The pages give no street address. One author name appears on the blog.
- **Official state:** the site says that each API is unofficial.

Conclusion: the service works now, and the measured Redfin data is good. The vendor is young and small, and it gives no real uptime record. Its prices and its product list changed much in 2026. Design the app so that a stop of RealtyAPI does not stop the app.

## 13. Question 11: MCP server, watchlist and n8n node

| Function | What it is | Help for this app |
|---|---|---|
| MCP server (`https://mcp.realtyapi.io/mcp`) | A remote server with OAuth and four read-only tools. `call_endpoint` uses credits. | No, for daily use. |
| Watchlist | RealtyAPI checks a property on a schedule and sends an email on a change. Each check costs 2 credits. The Free plan watches 5 properties. | No |
| n8n node (`n8n-nodes-realtyapi`) | A community node for n8n | No. The owner removes n8n. |
| Agent skill (`realtyapi/realtyapi-skills`) | Instruction files for a coding agent | Optional during the build. The OpenAPI files are sufficient. |
| OpenAPI files | Parameter definitions for each endpoint | Yes, for the client code. They have no response schemas. |

Reasons:

- **MCP server:** results go to the chat, not to the database. Each call uses credits outside the request counter of the app. With a PRO plan this can cause overage. The Scout MCP server must be the only path for Claude and Gemini.
- **Watchlist:** the daily refresh of the app already finds each price change and status change in the areas. One search page of 1,000 listings costs 1 credit. The Watchlist costs 2 credits for one property and one check. Its alerts go to email, not to the database.
- A watch for one property outside the areas is possible in the app with one detail request each day.

## 14. Question 12: the fallback API, HasData

### 14.1 Plan and price

Sources: https://hasdata.com/prices, https://hasdata.com/apis/redfin-api, https://hasdata.com/apis/zillow-api.

| Item | Value |
|---|---|
| Plan | Startup |
| Price with monthly payment | **59 USD each month. This is more than the budget.** |
| Price with annual payment | 49 USD each month, about 590 USD at one time (estimate from "Save $118") |
| Credits | 200,000 each month. One Zillow or Redfin request costs 10 credits. The plan thus gives 20,000 requests. |
| Concurrency | 5 |
| Failed request | No cost. "If your scraping request fails, the credits used are automatically refunded." |
| Unused credits | They expire at the end of the billing period. |
| Free plan | 1,000 credits, which is 100 requests |

### 14.2 Endpoints

- `GET https://api.hasdata.com/scrape/redfin/listing` with `keyword`, `type` and `page`.
- `GET https://api.hasdata.com/scrape/redfin/property` with `url`.
- `GET https://api.hasdata.com/scrape/zillow/listing` and `/scrape/zillow/property` with equivalent parameters.
- The key goes in the header `x-api-key`.
- `keyword` accepts a ZIP code, a city, a neighborhood or an address. The documentation shows no county parameter and no polygon parameter.
- The documentation gives no page size for Redfin. The Zillow page says "40+ listings" for one request.

### 14.3 Fields

The documentation pages have no response schema. The field names below come from the examples on the product pages.

- **Redfin listing and property:** `id`, `mlsId`, `url`, `homeType`, `status`, `price`, `beds`, `baths`, `area`, `yearBuilt`, `daysOnSite`, `address` (street, city, state, zipcode), `image` (one URL at `ssl.cdn-redfin.com`), `geo.latitude`, `geo.longitude`, `atAGlanceFacts`, `propertyDetails`, history events, `taxPaid`, `estimatedPrice`.
- **Zillow listing and property:** `id`, `url`, `homeType`, `status`, `price`, `estimatedValue`, `estimatedRent`, `daysOnZillow`, `livingArea`, `lotSize`, `yearBuilt`, `mlsId`, `address`, `agentInfo`, `brokerName`, `datePosted`, `description`, price history events, tax history, `hoaMonthlyFees`, `nearbySchools`.
- **Not shown:** a full photo list, open-house times, and coordinates for Zillow.
- This is a gap for the owner's demand for full pictures. A test with the 100 free requests must answer it.

### 14.4 Request estimate with HasData

- A page of about 40 listings gives about 275 requests for one refresh of 11,000 listings (estimate).
- A daily refresh is about 8,400 requests each month. Rule A adds about 3,000 detail requests.
- The total is about 11,400 of 20,000 requests each month (estimate). It fits in the Startup plan.
- The first load of 11,000 detail requests does not fit in the same month as a daily refresh. Decrease the refresh to each second day in that month.

### 14.5 Steps to change from RealtyAPI to HasData

Prepare these items in the first build:

1. Write one provider interface in the worker: `search(area, page)`, `detail(listing)` and `usage()`.
2. Convert each response to the Scout listing record inside the provider module. No other code reads a vendor field.
3. Use the Redfin property ID as the listing key (`redfin:<propertyId>`). Store the MLS ID and the Redfin path. The two vendors both return these values.
4. Store the provider name with each raw record and each run.
5. Count credits, not requests, in the budget guard. One HasData request is 10 credits.

Do these steps at the change:

1. Make a HasData account. Use the 100 free requests.
2. Record one listing response and one property response. Check the photo list, the coordinates and the page size.
3. Write the HasData provider module and its field map.
4. Make the area list: one `keyword` for each ZIP code of Salt Lake County and Ada County, and one for Lehi. Divide a ZIP code by price if it has more listings than the page limit.
5. Run one refresh with HasData in a test mode. Compare the count for each area with the last RealtyAPI run.
6. Change the provider setting. Keep the off-market rule stopped for the first two runs.
7. Stop the RealtyAPI purchases.

Conditions that start the change:

- The Redfin endpoints of RealtyAPI fail for more than 48 hours.
- RealtyAPI removes the Redfin API from its catalog.
- A price change puts the monthly cost above the budget.

Sequence of fallbacks:

1. Realtor.com endpoints of RealtyAPI, if only the Redfin endpoints fail. This needs a second field map.
2. HasData, if RealtyAPI stops.
3. The Redfin scraper of this project through a VPN, as the owner proposed. Use it only if the two APIs fail.

## 15. Question 13: guards

### 15.1 Request counter with a hard limit

1. Keep a usage table in Postgres: provider, month, day, request count, credit count.
2. Add to the counter in the same transaction that starts the request. Do this before the request.
3. Set a monthly limit and a daily limit in the settings table. Example for rule A with credits: 4,000 each month and 250 each day. Use a separate, one-time budget for the first load.
4. Refuse each request above a limit. Set the job state to "budget stop".
5. Read `x-credits-remaining` from each response. Compare it with the counter.
6. Stop all jobs if the vendor balance decreases faster than the counter. This shows an endpoint that costs more than 1 credit, or a second user of the key.
7. Give each job a maximum request count. A search refresh stops at 1.5 times the page count of the last run.
8. Apply the same limits to each manual refresh from the UI or from an MCP tool.

### 15.2 Limit at the vendor

1. Use prepaid credits. A balance of zero stops the spend (HTTP 402, from the OpenAPI text).
2. Buy a small quantity at one time, about one month of use. A stop of the service then loses little money.
3. If the owner uses the PRO plan, no vendor limit exists. A payment card with a monthly limit is a possible external guard.

### 15.3 Stop rule for errors

| Response | Action |
|---|---|
| 401, 403 | Stop all jobs of the provider. Send an alert. Do not try again. |
| 402 | Stop all jobs. Send an alert: "no credits". |
| 400, 404 | Do not try again. Record the parameters. Stop the run after 5 such errors. |
| 429 | Wait for the `Retry-After` time. Try again two times at most. Then stop the provider for one hour. |
| 500, 502, 503, timeout | Try again three times at most, with a longer delay each time. |
| 5 failures in sequence, or more than 20 percent failures in one run | Stop the provider until the next day. Send an alert. |
| 200 with zero results for a county | Count it as an error. Do not change listings. |

- No job starts again automatically without a limit. A code comment records about 29,000 failed scrapes in October 2026 in the old system.
- A provider has an "enabled" switch in the database. The default is "disabled".

### 15.4 Schema check for responses

1. Define a strict model for the fields that the app reads. RealtyAPI publishes no response schema, so the model comes from the test responses.
2. Check the top level: `searchResults` is a list, and `nextPage` is a boolean.
3. Check each row: `propertyId`, `listingId`, coordinates and price type.
4. Check that the coordinates are in the United States. Assign the area with a point-in-polygon test.
5. If more than 2 percent of the rows fail, mark the run as "schema failure". Do not write listings. Keep the raw response. Send an alert.
6. Record an unknown status code or an unknown label as a warning. Do not guess its meaning.
7. Get each OpenAPI file one time each week. This costs no credit. Send an alert when the file changes.

### 15.5 Complete-refresh check

1. Mark a refresh as complete only when the last page had `nextPage` false and no page failed.
2. Compare the count for each area with the last run. A difference of more than 30 percent stops the off-market rule for that run.
3. Remove duplicate rows by `propertyId`.
4. Change a listing to off-market only after two or three complete refreshes with no row for it. The test found that a page set can miss rows.
5. Read one page at a time. One page is 5 to 7 MB.

### 15.6 Alert to the owner

Send an alert in the app and by email for each of these events:

- The usage reaches 50, 80 and 95 percent of the monthly limit.
- A budget stop, an error stop or a schema failure occurs.
- The vendor balance and the counter do not agree.
- The vendor balance is less than the need for 7 days.
- The count for an area changes by more than 30 percent.
- An OpenAPI file changes.

Send one summary line each day: requests today, requests in the month, and the forecast for the month end.

### 15.7 Other guards

- Keep the API key only in the worker environment. Do not put it in a URL, a log line or the browser.
- Permit outbound traffic from the worker to `*.realtyapi.io` for listings. Permit no portal host.
- Permit one refresh at a time with a database lock.
- Do not request details again for a listing with no change.
- Accept only the known photo hosts in the image proxy.

## 16. Options for this app

| Option | Monthly cost | Fit | Main reason |
|---|---|---|---|
| RealtyAPI Redfin endpoints with prepaid credits | 13 to 35 USD (estimate), plus about 55 USD one time | Strong | Measured data, fewest requests, a stop at zero balance |
| RealtyAPI Redfin endpoints with the PRO plan | 49 USD | Possible | Lower price for each request, but 16,000 unused requests and automatic overage |
| RealtyAPI Realtor.com endpoints | 26 to 49 USD (estimate) | Possible, as the second source | Clean detail data, but not tested and 5 times more search requests |
| RealtyAPI Zillow endpoints | Not known | Weak | Removed from the public site, no documentation pages, 1,000 results for one search |
| RealtyAPI Homes.com endpoints | More than 49 USD is probable | Weak | 40 results for each page |
| HasData Startup | 59 USD (more than the budget), or 49 USD with annual payment | Possible, as the fallback | Established vendor, but a full photo list is not confirmed |
| Redfin scraper of this project with a VPN | About 5 to 15 USD (estimate) | Weak, last fallback | Fragile, and it needs the browser container again |

## 17. Recommendation

**Use the Redfin endpoints of RealtyAPI with prepaid credits.**

1. Confirm the credit price list in the dashboard. Confirm that no purchase is below 0.005 USD value, and find the minimum purchase.
2. Examine the billing settings in the dashboard for an overage switch and for alerts.
3. Use the remaining free requests for three checks:
   - One request with a wrong parameter. Read `x-credits-remaining` to learn if a failed request costs a credit.
   - One `/search/bypolygon` request for the Lehi city boundary.
   - About 10 Realtor.com requests, to record the search fields for the second source.
4. Build the provider interface, the request counter and the guards of section 15 before the first paid request.
5. Buy credits for the first load. Exclude builder floor plans from the detail requests. The cost is about 45 to 55 USD one time (estimate).
6. Run one search refresh each day (12 requests). Request details only for new listings (rule A).
7. Buy about one month of credits at one time after the first load.
8. Serve all pictures through an image proxy at Cloudflare.
9. Store each raw response and each listing in the Scout database. The database stays the center. A stop of RealtyAPI then removes only the updates.
10. Change to the PRO plan only if the measured use is more than 9,800 requests each month.

**Fallback: HasData, Startup plan.** Prepare the provider interface now. Make the HasData field map only when a condition of section 14.5 occurs. Tell the owner that the monthly payment is 59 USD.

## 18. Open questions

1. Does a failed request or an empty result cost a credit?
2. Does a request cost the same credits on a paid account as on the Free plan?
3. What is the price of a small credit purchase, and what is the minimum purchase?
4. Does the service use plan requests or credits first when an account has the two?
5. Does the dashboard have an overage switch?
6. Does the Free plan stop with HTTP 402 at 250 requests?
7. Do Redfin photo URLs stay valid after a listing is sold?
8. Does the Redfin image host accept requests from a Cloudflare Worker?
9. What do the Realtor.com search results contain? The documentation gives only a text description.
10. Does the owner renew trust after 2026-12-20? Check that the domain registration continues.
11. Does a HasData property response include all photos?

## 19. Sources

RealtyAPI:

- Index of all endpoints: https://www.realtyapi.io/llms.txt
- OpenAPI files: https://redfin.realtyapi.io/openapi.json, https://realtor.realtyapi.io/openapi.json, https://zillow.realtyapi.io/openapi.json, https://homes.realtyapi.io/openapi.json
- Prices: https://www.realtyapi.io/pricing and https://www.realtyapi.io/docs/pricing
- Credits: https://www.realtyapi.io/docs/api-credits
- Rate limits: https://www.realtyapi.io/docs/rate-limits
- Status codes: https://www.realtyapi.io/docs/status-codes
- OpenAPI help page: https://www.realtyapi.io/docs/integrations/openapi
- MCP server: https://www.realtyapi.io/docs/integrations/mcp
- n8n node: https://www.realtyapi.io/docs/integrations/n8n
- Agent skills: https://www.realtyapi.io/docs/integrations/agent-skills
- Watchlist text: https://www.realtyapi.io/
- Terms of service: https://www.realtyapi.io/terms-of-service
- Privacy policy: https://www.realtyapi.io/privacy-policy
- Refund policy: https://www.realtyapi.io/refund-policy
- About page: https://www.realtyapi.io/about-us
- Status page: https://www.realtyapi.io/status
- Zillow page that returns "API Not Found": https://www.realtyapi.io/api/zillow
- Redfin endpoint pages: https://www.realtyapi.io/api/redfin/searchbyregionid and https://www.realtyapi.io/api/redfin/detailsbyaddress
- Realtor.com endpoint pages: https://www.realtyapi.io/api/realtor/searchbylocation and https://www.realtyapi.io/api/realtor/detailsbyaddress
- Homes.com endpoint page: https://www.realtyapi.io/api/homes/detailsbyid
- Blog post with wrong host and header: https://www.realtyapi.io/blog/how-to-get-property-data-from-zillow-using-an-api-2026-guide
- Site map: https://www.realtyapi.io/sitemap-apis.xml

RealtyAPI history:

- Archived price page of 2026-04-30: https://web.archive.org/web/20260430125255/https://realtyapi.io/pricing
- GitHub account: https://github.com/realtyapi
- Skill file: https://github.com/realtyapi/realtyapi-skills
- npm record: https://registry.npmjs.org/n8n-nodes-realtyapi
- Competitor test of October 2026: https://www.openwebninja.com/blog/zillow-api
- RapidAPI product with the new name: https://rapidapi.com/oneapiproject/api/zllw-working-api
- Third-party page with the move notice: https://glama.ai/mcp/servers/BACH-AI-Tools/bachai-zillow-working-api/schema
- Domain record: WHOIS query for realtyapi.io on 2026-11-14.

Test and project files:

- `docs/rebuild/research/realtyapi-test.md`
- `docs/rebuild/research/listing-apis.md`
- `docs/rebuild/code/realestate.md`
- `docs/rebuild/code/db-schema.md`
- `scout/backend/app/services/realestate.py` line 206 and `scout/backend/app/routers/meta.py` line 121

Turnover data:

- https://fred.stlouisfed.org/series/NEWLISCOU49035
- https://fred.stlouisfed.org/series/PENLISCOU49035
- https://fred.stlouisfed.org/series/PRIREDCOU49035
- https://fred.stlouisfed.org/series/NEWLISCOU16001
- https://fred.stlouisfed.org/series/PENLISCOU16001
- https://fred.stlouisfed.org/series/PRIREDCOU16001

HasData:

- Prices: https://hasdata.com/prices
- Redfin API page: https://hasdata.com/apis/redfin-api
- Zillow API page: https://hasdata.com/apis/zillow-api
- Redfin listing documentation: https://docs.hasdata.com/apis/redfin/listing
- Redfin property documentation: https://docs.hasdata.com/apis/redfin/property
- Zillow listing documentation: https://docs.hasdata.com/apis/zillow/listing
- Zillow property documentation: https://docs.hasdata.com/apis/zillow/property

Cloudflare:

- Workers prices: https://developers.cloudflare.com/workers/platform/pricing/
- Images prices: https://developers.cloudflare.com/images/pricing/

Portal terms (third-party records):

- Redfin: https://conductatlas.com/platform/redfin/redfin-terms-of-use/prohibition-on-automated-scraping/
- Realtor.com: https://webscraping.ai/faq/realtor-com-scraping/what-are-the-penalties-for-scraping-realtor-com-against-their-policy

## Verification

Date: 2026-11-14. A second agent checked the claims of this report against the primary sources. It sent no request to a portal and no request to a RealtyAPI data endpoint.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | Redfin search returns up to 1,000 results for each page. Paging stops when `nextPage` is false. | Confirmed | https://redfin.realtyapi.io/openapi.json (`resultCount`: "Default: 100 ; Maximum: 1000". `page`: "Use pagination until `nextPage = False`"). Also `realtyapi-test.md` rows 3 to 8. |
| 2 | Each successful call typically costs 1 credit. Each search page costs one request (6 pages cost 6 credits). | Confirmed | https://www.realtyapi.io/docs/api-credits ("typically consumes 1 credit"). The per-page cost comes from the measurement in `realtyapi-test.md`, not from the documentation. |
| 3 | PRO is 49 USD for 20,000 requests with automatic overage. Credits start at 0.005 USD and never expire. | Confirmed | https://www.realtyapi.io/pricing ("Overage applies automatically", "Credits never expire and start at just $0.005 per request", range 1K to 1M credits). |
| 4 | The OpenAPI file documents HTTP 402 when no credits remain (not tested). | Confirmed | https://redfin.realtyapi.io/openapi.json, component `PaymentRequired`: "No credits remaining on the API key." Behavior is still not tested. |
| 5 | On 2026-04-30 PRO was 20 USD and credits started at 0.003 USD. | Unverifiable | https://web.archive.org/web/20260430125255/https://realtyapi.io/pricing. The fetch tool cannot read web.archive.org. The change of price is not necessary for the recommendation. |
| 6 | The Zillow API pages on the RealtyAPI site return "API Not Found". | Confirmed | https://www.realtyapi.io/api/zillow ("The requested API could not be found"). |
| 7 | The terms have no storage clause. They prohibit resale or redistribution of API access. Either party can terminate at any time. | Confirmed | https://www.realtyapi.io/terms-of-service (Section 4.2, Section 10, last updated January 7, 2026). |
| 8 | HasData Startup is 59 USD with monthly payment for 200,000 credits. A Redfin or Zillow request costs 10 credits. Failed requests cost nothing. | Confirmed, with a note | https://hasdata.com/prices shows "$49 /mo" as the default (annual) price. The 59 USD monthly price is derived: the FAQ on https://hasdata.com/apis/redfin-api says monthly billing starts at "$2.95" per 1,000 requests (2.95 x 20 = 59 USD), and "Save $118" equals 2 x 59. The 10 credits: https://docs.hasdata.com/basics/pricing.md and https://docs.hasdata.com/apis/redfin/listing.md. Failed requests: "failed or blocked requests won't cost anything". Note: HasData uses the word "not charged", not "refunded". A search snippet showed "5 API Credits" for Redfin Listing, but the current documentation page says 10. |
| 9 | The Cloudflare Images free quantity is 5,000 unique transformations each month. | Confirmed | https://developers.cloudflare.com/images/pricing/. Above the limit, new transformations return error 9422. No charge occurs. |

### Calculation check

All main calculations are correct within rounding:

- 12 x 30.4 = 364.8, about 365 requests each month.
- Rule A: 365 + 2,190 = 2,555. 365 + 3,066 = 3,431. Cost 12.78 to 17.16 USD.
- Rule B: 2,555 + 2,590 = 5,145. 3,431 + 3,626 = 7,057. Cost 25.73 to 35.29 USD.
- Rule C low: 5,145 + 4,380 = 9,525. The report says 9,540. This is a small rounding error. The cost stays about 48 USD.
- First load: 10,946 + 12 = 10,958, about 55 USD. PRO first month: 10,960 + 3,431 = about 14,400.
- Twelve months: 55 + 12 x 13 = 211. 55 + 12 x 17 = 259. Rule B: 367 to 475.
- Break-even: 49 / 0.005 = 9,800 requests.
- FRED totals: 1,120 + 996 + 76 = 2,192. 1,800 + 672 + 122 = 2,594. Factor: 10,946 / 7,820 = 1.40.
- Price increase: (49 - 20) / 20 = 145 percent (not verified, see claim 5).

Small errors:

1. Section 8.5 rule C low value: 9,525, not 9,540.
2. Section 14.4: the first HasData load does fit in one month if the first month has no separate rule A details. 11,000 + 8,360 = 19,360 of 20,000. With rule A details also, 22,360 does not fit. The margin is too small. The advice to refresh each second day in that month stays correct.
3. Section 16: PRO with rule A leaves about 16,600 to 17,400 requests unused, not "16,000". The conclusion does not change.
4. Section 14.1: "Failed request ... automatically refunded" is a HasData FAQ quote. The documentation says that failed requests are not charged. The effect is the same.

### Weakest part of the recommendation

1. **Prepaid credits are not confirmed for this account.** The price page says "start at" 0.005 USD and gives a range of 1K to 1M credits. The real price for a small purchase and the minimum purchase are visible only in the dashboard. If a 1,000-credit purchase costs much more than 0.005 USD each, the cost comparison with PRO changes.
2. **The 402 stop is documented, not tested.** If credits and a plan exist together, the order of use is not known. The app counter is thus the real guard. Build it first, as the report says.
3. **The image proxy is not tested.** The Redfin image host can refuse requests from Cloudflare Worker addresses. Then the app must link pictures directly, and home devices contact the Redfin host. Test the proxy with 20 old thumbnail URLs before the build depends on it.
4. **The vendor can stop.** RealtyAPI is young. It removed Zillow from its public site. Redfin can block RealtyAPI. The HasData fallback costs 59 USD each month with monthly payment (more than the budget), and a full photo list from HasData is not confirmed.

### Result

The recommendation stays correct with the checked facts. No claim was refuted. One claim (the archived price of 2026-04-30) is unverifiable with the tools of this run.
